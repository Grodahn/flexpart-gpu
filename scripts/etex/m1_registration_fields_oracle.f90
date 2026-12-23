program m1_registration_fields_oracle
  ! Observe the unchanged regional metre-coordinate winds for the #292 registration.
  !
  ! Without a query file, the program writes the complete prepared U/V/W grids of the
  ! three admitted analyses and the largest error of the original binary32 cosine.
  ! With one, it writes for each independent point the three original wind routes of a
  ! turbulence-free step: interpol_wind, interpol_wind_short and the PBL route
  ! interpol_pbl/interpol_pbl_short. No point depends on another one, no position is
  ! advanced and no trajectory exists.
  use par_mod, only: dp, numpf, pi180
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, ipin, &
    loutrestart, lcw, memind, memtime, numthreads
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, nxfield, ny, &
    nuvz, nwz, nz, nuvzmax, nwzmax, height, uu, vv, ww, dxconst, dyconst, ustar, wstar, oli
  use verttransform_mod, only: verttransform_ecmwf
  use interpol_mod, only: alloc_interpol, init_interpol, interpol_wind, interpol_wind_short, &
    interpol_pbl, interpol_pbl_short, u, v, w
  implicit none
  integer, parameter :: nx_grid=65, ny_grid=41, levels=138, interval=10800
  character(len=10), parameter :: members(3)=['1994102321','1994102400','1994102403']
  character(len=1024) :: input_dir, output_dir, query_file
  integer :: member, stream, point, points, bracket, loaded, seconds
  real :: x, y, z, rho_here, rho_gradient
  real(kind=dp) :: position(3)
  real :: winds(9)
  real, allocatable :: native_u(:,:,:), native_v(:,:,:), native_w(:,:,:), pv(:,:,:)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, output_dir)
  call get_command_argument(3, query_file)
  if (len_trim(input_dir)==0 .or. len_trim(output_dir)==0 .or. numpf/=1) error stop 'invalid oracle arguments'
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0
  ipin=0; loutrestart=-1; lcw=.false.; numthreads=1
  path(3)=trim(input_dir)//'/'
  length(3)=len_trim(path(3))
  allocate(wfname(size(members)))
  do member=1,size(members)
    wfname(member)=members(member)//'/complete.grib'
  enddo
  call gridcheck_ecmwf
  if (nxfield/=nx_grid .or. ny/=ny_grid .or. nxmax/=nx_grid .or. nymax/=ny_grid .or. &
      nuvz/=levels .or. nwz/=levels .or. nz/=levels .or. lprecint) error stop 'unexpected ERA5 reader layout'
  allocate(native_u(0:nxmax-1,0:nymax-1,nuvzmax), native_v(0:nxmax-1,0:nymax-1,nuvzmax), &
    native_w(0:nxmax-1,0:nymax-1,nwzmax), pv(0:nxmax-1,0:nymax-1,nuvzmax))
  ! PV is an unrelated output of the transform. No sample uses it.
  pv=0.

  if (len_trim(query_file)==0) then
    do member=1,size(members)
      call load(member,1)
      open(newunit=stream,file=trim(output_dir)//'/'//members(member)//'.prepared.f32', &
        status='new',access='stream',form='unformatted',action='write')
      write(stream) height(1:levels),dxconst,dyconst,uu(:,:,1:levels,1),vv(:,:,1:levels,1),ww(:,:,1:levels,1)
      close(stream)
    enddo
    call observe_cosine
    stop
  endif

  call alloc_interpol
  ! The PBL route also reads the turbulence scales. They do not enter the winds.
  ustar=0.; wstar=0.; oli=0.
  open(newunit=stream,file=trim(query_file),status='old',access='stream',form='unformatted',action='read')
  read(stream) points
  open(newunit=member,file=trim(output_dir)//'/samples.f32',status='new',access='stream', &
    form='unformatted',action='write')
  loaded=0
  do point=1,points
    read(stream) bracket,seconds,position
    if (bracket/=loaded) call select_bracket(bracket)
    if (seconds<memtime(1) .or. seconds>memtime(2)) error stop 'query outside its bracket'
    x=real(position(1)); y=real(position(2)); z=real(position(3))
    call interpol_wind(seconds,x,y,z,0.)
    winds(1:3)=[u,v,w]
    call interpol_wind_short(seconds,x,y,z,0.)
    winds(4:6)=[u,v,w]
    call init_interpol(seconds,x,y,z,0.)
    call interpol_pbl(seconds,x,y,z,0.,1)
    call interpol_pbl_short(z,rho_here,rho_gradient,1)
    winds(7:9)=[u,v,w]
    write(member) winds
  enddo
  close(member)
  close(stream)

contains

  subroutine observe_cosine
    ! update_xy evaluates cos of a binary32 angle. Compare it with binary64 on every
    ! binary32 angle of the grid, 43 to 53 degrees north.
    integer :: bits, first, last
    real(kind=dp) :: exact, error
    first=transfer(43.*pi180,first)
    last=transfer(53.*pi180,last)
    error=0._dp
    do bits=first,last
      exact=cos(real(transfer(bits,1.),kind=dp))
      error=max(error,abs(real(cos(transfer(bits,1.)),kind=dp)-exact)/exact)
    enddo
    open(newunit=stream,file=trim(output_dir)//'/cosine.txt',status='new',action='write')
    write(stream,'(i0,1x,i0,1x,es23.16)') first,last,error
    close(stream)
  end subroutine

  subroutine load(index,slot)
    integer, intent(in) :: index,slot
    call readwind_ecmwf(index,slot,native_u,native_v,native_w)
    call verttransform_ecmwf(slot,native_u,native_v,native_w,pv)
  end subroutine

  subroutine select_bracket(number)
    ! Rotate the two memory slots as getfields does: the later member is read into the older slot.
    integer, intent(in) :: number
    if (number==1 .and. loaded==0) then
      call load(1,1)
      call load(2,2)
      memind(1:2)=[1,2]
      memtime(1:2)=[0,interval]
    else if (number==2 .and. loaded==1) then
      call load(3,1)
      memind(1:2)=[2,1]
      memtime(1:2)=[interval,2*interval]
    else
      error stop 'queries must be ordered by bracket'
    endif
    loaded=number
  end subroutine
end program
