program paired_weather_oracle
  ! Observe the grid, heights and winds that FLEXPART 11.2 holds for the paired
  ! early benchmark (#199). Only the original reader and transform run; nothing moves.
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, ipin, &
    loutrestart, lcw, numthreads
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, nxfield, ny, &
    nuvz, nwz, nz, nuvzmax, nwzmax, height, uu, vv, ww, xlon0, ylat0, dx, dy, xglobal, sglobal, nglobal
  use verttransform_mod, only: verttransform_ecmwf
  implicit none
  character(len=1024) :: input_dir, output_file, member_name
  integer :: member, members, stream
  real, allocatable :: native_u(:,:,:), native_v(:,:,:), native_w(:,:,:), pv(:,:,:)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, output_file)
  members=command_argument_count()-2
  if (members<2) error stop 'at least two members are required'
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0
  ipin=0; loutrestart=-1; lcw=.false.; numthreads=1
  path(3)=trim(input_dir)//'/'
  length(3)=len_trim(path(3))
  allocate(wfname(members))
  do member=1,members
    call get_command_argument(member+2, member_name)
    wfname(member)=trim(member_name)
  enddo
  call gridcheck_ecmwf
  if (xglobal .or. sglobal .or. nglobal) error stop 'the domain must be regional'
  allocate(native_u(0:nxmax-1,0:nymax-1,nuvzmax), native_v(0:nxmax-1,0:nymax-1,nuvzmax), &
    native_w(0:nxmax-1,0:nymax-1,nwzmax), pv(0:nxmax-1,0:nymax-1,nuvzmax))
  pv=0.
  open(newunit=stream,file=trim(output_file),status='new',access='stream',form='unformatted',action='write')
  write(stream) nxfield,ny,nz,members
  write(stream) xlon0,ylat0,dx,dy
  do member=1,members
    call readwind_ecmwf(member,1,native_u,native_v,native_w)
    call verttransform_ecmwf(1,native_u,native_v,native_w,pv)
    write(stream) height(1:nz),uu(0:nxfield-1,0:ny-1,1:nz,1),vv(0:nxfield-1,0:ny-1,1:nz,1), &
      ww(0:nxfield-1,0:ny-1,1:nz,1)
  enddo
  close(stream)
end program
