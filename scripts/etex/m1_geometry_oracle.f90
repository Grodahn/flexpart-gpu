program m1_geometry_oracle
  ! Observe the same regional reader arrays and height call as the non-ETA transform.
  use par_mod, only: numpf
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, &
    nxfield, ny, nuvz, nwz, nz, nuvzmax, nwzmax, nzmax, ps, oro, tt2, td2, qvh, tth, akm, bkm
  use verttransform_mod, only: verttransform_ecmwf_heights
  implicit none
  integer, parameter :: slot=1, member_count=3
  character(len=10), parameter :: members(member_count)=['1994102321','1994102400','1994102403']
  character(len=1024) :: input_dir, output_dir
  integer :: member, stream, k
  real, allocatable :: u(:,:,:), v(:,:,:), w(:,:,:), pressure(:,:,:), rho(:,:,:)
  real, allocatable :: derivative(:,:,:), center_agl(:,:,:), interface_agl(:,:,:), interface_pressure(:,:,:)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, output_dir)
  if (len_trim(input_dir)==0 .or. len_trim(output_dir)==0 .or. numpf/=1) error stop 'invalid oracle arguments'
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0
  path(3)=trim(input_dir)//'/'
  length(3)=len_trim(path(3))
  allocate(wfname(member_count))
  do member=1,member_count
    wfname(member)=members(member)//'/complete.grib'
  enddo
  call gridcheck_ecmwf
  if (nxfield/=65 .or. ny/=41 .or. nxmax/=65 .or. nymax/=41 .or. &
      nuvz/=138 .or. nwz/=138 .or. nz/=138 .or. lprecint) error stop 'unexpected ERA5 reader layout'
  allocate(u(0:nxmax-1,0:nymax-1,nuvzmax), v(0:nxmax-1,0:nymax-1,nuvzmax), w(0:nxmax-1,0:nymax-1,nwzmax))
  allocate(pressure(0:nxmax-1,0:nymax-1,nuvzmax), rho(0:nxmax-1,0:nymax-1,nuvzmax), &
    derivative(0:nxmax-1,0:nymax-1,nzmax), center_agl(0:nxmax-1,0:nymax-1,nuvzmax), &
    interface_agl(0:nxmax-1,0:nymax-1,nuvzmax), interface_pressure(0:nxmax-1,0:nymax-1,nwz))

  do member=1,member_count
    call readwind_ecmwf(member,slot,u,v,w)
    call verttransform_ecmwf_heights(nxmax-1,nymax-1,tt2(:,:,1,slot),td2(:,:,1,slot), &
      ps(:,:,1,slot),qvh(:,:,:,slot),tth(:,:,:,slot),pressure,rho,derivative,center_agl,interface_agl)
    do k=1,nwz
      ! #30's direct oracle exposes the reader's half-level A/B pressure this way.
      interface_pressure(:,:,k)=akm(k)+bkm(k)*ps(:,:,1,slot)
    enddo
    open(newunit=stream,file=trim(output_dir)//'/'//members(member)//'.geometry.f32', &
      status='new', access='stream',form='unformatted',action='write')
    write(stream) ps(:,:,1,slot),oro,w(:,:,1:nwz),pressure(:,:,1:nuvz),center_agl(:,:,1:nuvz), &
      interface_pressure,interface_agl(:,:,1:nwz)
    close(stream)
  enddo
end program
