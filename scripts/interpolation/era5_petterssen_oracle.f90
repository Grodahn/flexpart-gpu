program era5_petterssen_oracle
  ! The unchanged reader and meter-height routines supply the reference winds.
  use par_mod, only: dp, pi180, numpf
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, &
    ipin, loutrestart, lcw, memind, memtime
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, &
    nuvzmax, nwzmax, nxfield, ny, nlev_ec, nuvz, nwz, nz, height, dxconst, dyconst, dy, ylat0
  use verttransform_mod, only: verttransform_ecmwf
  use interpol_mod, only: interpol_wind, interpol_wind_short, u, v, w
  implicit none
  character(len=10), parameter :: cases(4) = ['1994102321','1994102400','1994102403','1994102406']
  integer, parameter :: dt=60, interval=10800
  integer :: output, member
  real, allocatable :: native_u(:,:,:), native_v(:,:,:), native_w(:,:,:), pv(:,:,:)
  real :: first(3), predicted_wind(3)
  real(kind=dp) :: current(3), predicted(3)
  character(len=1024) :: input_dir, output_dir

  call get_command_argument(1, input_dir)
  call get_command_argument(2, output_dir)
  if (len_trim(input_dir)==0 .or. len_trim(output_dir)==0) error stop 'missing replay directory'
  if (numpf/=1) error stop 'expected the pinned single-member build'
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0
  ipin=0; loutrestart=-1; lcw=.false.
  path(3)=trim(input_dir)//'/'
  length(3)=len_trim(path(3))
  allocate(wfname(4))
  do member=1,4
    wfname(member)=cases(member)//'/complete.grib'
  enddo
  call gridcheck_ecmwf
  if (nxfield/=65 .or. ny/=41 .or. nxmax/=65 .or. nymax/=41 .or. nlev_ec/=137 .or. &
      nwz/=138 .or. nuvz/=138 .or. nz/=138 .or. lprecint) error stop 'unexpected ERA5 reader grid'
  allocate(native_u(0:nxmax-1,0:nymax-1,nuvzmax), native_v(0:nxmax-1,0:nymax-1,nuvzmax), &
    native_w(0:nxmax-1,0:nymax-1,nwzmax), pv(0:nxmax-1,0:nymax-1,nuvzmax))
  ! PV is an unrelated output of the transform. No oracle sample uses it.
  pv=0.
  call member_into(1,1)
  call member_into(2,1)
  call member_into(3,2)
  memind(1:2)=[1,2]
  memtime(1:2)=[0,interval]

  open(newunit=output,file=trim(output_dir)//'/oracle.txt',status='new',action='write')
  write(output,'(*(ES24.16E3,1X))') height
  current=[24.5_dp,20.5_dp,100._dp]
  call oracle_step(interval-dt)
  call member_into(4,1)
  memind(1:2)=[2,1]
  memtime(1:2)=[interval,2*interval]
  call oracle_step(interval)

  ! Original regional west edge at ground, halfway through the second bracket.
  call interpol_wind(interval+interval/2,0.,20.5,0.,0.)
  write(output,'(*(ES24.16E3,1X))') u,v,w
  close(output)

contains

  subroutine member_into(index,slot)
    integer, intent(in) :: index,slot
    integer :: stream
    call readwind_ecmwf(index,slot,native_u,native_v,native_w)
    open(newunit=stream,file=trim(output_dir)//'/'//cases(index)//'.uv.f32', &
      status='new',access='stream',form='unformatted',action='write')
    write(stream) native_u,native_v
    close(stream)
    call verttransform_ecmwf(slot,native_u,native_v,native_w,pv)
  end subroutine

  subroutine oracle_step(time)
    integer, intent(in) :: time
    call interpol_wind(time,real(current(1)),real(current(2)),real(current(3)),0.)
    first=[u,v,w]
    predicted=displaced(current,first)
    call interpol_wind_short(time+dt,real(predicted(1)),real(predicted(2)),real(predicted(3)),0.)
    predicted_wind=[u,v,w]
    write(output,'(*(ES24.16E3,1X))') current,first,predicted,predicted_wind
    ! This direct arithmetic is a reference for the interior, process-free step.
    ! The original corrector applies half the wind difference at the predicted latitude.
    current=displaced(predicted,0.5*(predicted_wind-first))
    write(output,'(*(ES24.16E3,1X))') current
  end subroutine

  function displaced(position,wind) result(next)
    real(kind=dp), intent(in) :: position(3)
    real, intent(in) :: wind(3)
    real(kind=dp) :: next(3)
    next=position+real([wind(1)*dt*(dxconst/cos((real(position(2))*dy+ylat0)*pi180)), &
      wind(2)*dt*dyconst,wind(3)*dt],kind=dp)
  end function
end program